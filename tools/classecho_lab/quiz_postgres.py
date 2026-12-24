"""Disposable PostgreSQL classroom. Never read application credentials or a business database."""

import ast
import asyncio
import inspect
import os
import secrets
import tempfile
from pathlib import Path
from unittest.mock import patch

import assistant_postgres as lab


def identity():
    return secrets.token_hex(16)


async def trial(client, db, rooms):
    from fastapi import HTTPException

    from classroom_app.db.schema_classecho import ensure_classecho_schema
    from classroom_app.db.schema_classroom_activity import (
        ensure_classroom_activity_schema,
    )
    from classroom_app.routers import classroom_interactions as router
    from classroom_app.services import classroom_interaction_service as live
    from tools.classecho_lab.companion.fixture import web

    with db() as c:
        # Same columns, constraints and foreign keys as the portable schema.
        for node in ast.walk(ast.parse(inspect.getsource(ensure_classroom_activity_schema))):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and node.value.strip().startswith("CREATE TABLE IF NOT EXISTS classroom_live_")
            ):
                c.execute(node.value.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY"))
        ensure_classecho_schema(c)
        ensure_classecho_schema(c)
        cookies = [web(c, i) for i in range(100, 105)]

    def web_headers(index=0):
        return {
            "Origin": "http://127.0.0.1",
            "x-classecho-intent": "quiz-v1",
            "cookie": "access_token=" + cookies[index],
        }

    q = {"title": "合成检验", "prompt": "路由匹配", "options": ["较短", "较长"], "correct": 1}
    templates = []

    async def draft(i, parent=None):
        r = await client.post(
            lab.BASE + "classrooms/" + str(200 + i) + "/assistant-drafts",
            headers=web_headers(i),
            json=dict(templates[i], command_id=identity(), quiz=q, parent=parent),
        )
        assert r.status_code == 200, r.text[:200]
        url = lab.BASE + "assistant-drafts/" + r.json()["draft_id"]
        res = await client.post(url + "/preview", json={"revision": 1}, headers=web_headers(i))
        assert res.status_code == 200, res.text[:200]
        assert res.json()["eligible"] == 40
        return url, {
            "revision": 1,
            "confirmed": True,
            "command_id": identity(),
            "confirmation": res.json()["confirmation"],
        }

    async def send(index, spec):
        url, body = spec
        return await client.post(url + "/publish", json=body, headers=web_headers(index))

    for i, room in enumerate(rooms[:5]):
        r = await client.post(
            lab.BASE + "classroom-runs",
            headers=lab.headers(room["host"]),
            json=lab.command(offering=room["offering"], lesson=room["lesson"]),
        )
        templates.append({"epoch": 1, "version": 1, "reviewed": True, "run_id": r.json()["run_id"]})

    def old():
        try:
            with db() as c:
                live.create_activity(
                    c,
                    200,
                    {"id": 100, "role": "teacher", "name": "Lab"},
                    dict(q, kind="quiz", options=[{"label": "a", "is_correct": True}, {"label": "b"}]),
                )
            return 200
        except HTTPException as e:
            return e.status_code

    with (
        patch.object(router, "_record_interaction_behavior") as track,
        patch.object(router, "_broadcast_changed") as broadcast,
    ):
        spec = await draft(0)
        batch = await asyncio.gather(*(send(0, spec) for _ in range(100)))
        assert all(r.status_code == 200 for r in batch), [r.status_code for r in batch]
        ids = {r.json()["activity_id"] for r in batch}
        assert len(ids) == 1 and track.call_count == broadcast.await_count == 1
        assert (await send(0, (spec[0], dict(spec[1], command_id=identity())))).json()["activity_id"] in ids
        assert (await client.get(spec[0] + "/receipt", headers=web_headers())).json()["activity_id"] in ids
        assert track.call_count == broadcast.await_count == 1
        for _ in range(4):
            assert await asyncio.to_thread(old) == 200
        extra = await draft(0)
        other, published = await asyncio.gather(asyncio.to_thread(old), send(0, extra))
        assert sorted([other, published.status_code]) == [200, 400]
        with db() as c:
            assert c.execute("SELECT COUNT(*) n FROM classroom_live_activities").fetchone()["n"] == 6
            assert c.execute("SELECT COUNT(*) n FROM classroom_live_options").fetchone()["n"] == 12
        cohort = await asyncio.gather(*(draft(i) for i in range(1, 5)))
        more = await asyncio.gather(*(send(i + 1, spec) for i, spec in enumerate(cohort)))
        assert all(r.status_code == 200 for r in more)
        activities = [next(iter(ids)), *(r.json()["activity_id"] for r in more)]

        def vote(i):
            with db() as c:
                aid = activities[i // 40]
                choice = c.execute(
                    "SELECT id FROM classroom_live_options WHERE activity_id=? AND sort_order=?", (aid, i % 2)
                ).fetchone()[0]
                live.respond_to_activity(
                    c, aid, {"role": "student", "id": i + 1, "name": "Lab"}, {"option_id": choice}
                )

        await asyncio.gather(*(asyncio.to_thread(vote, i) for i in range(200)))
        checks = await asyncio.gather(
            *(client.get(s[0] + "/comparison", headers=web_headers(i)) for i, s in enumerate([spec, *cohort]))
        )
        assert all(
            r.json()["current"]["answered"] == 40 and r.json()["current"]["correct"] == 20 for r in checks
        ), [r.text[:100] for r in checks]
        from classroom_app.services import classecho_quiz as quiz

        with db() as c:
            plans = {}
            for name, query, args in (
                (
                    "owner",
                    "SELECT draft_id FROM ce_assistant_drafts WHERE teacher=? AND offering=? ORDER BY updated DESC LIMIT 100",
                    (100, 200),
                ),
                (
                    "receipt",
                    "SELECT activity_id FROM ce_activity_links WHERE draft_id=?",
                    (spec[0].split("/")[-1],),
                ),
                (
                    "parent",
                    "SELECT activity_id FROM ce_activity_links WHERE run_id=? AND parent_activity=?",
                    (templates[0]["run_id"], activities[0]),
                ),
                (
                    "expiry",
                    "SELECT draft_id FROM ce_assistant_drafts WHERE expires<=? ORDER BY expires LIMIT 100",
                    (quiz.auth.now(),),
                ),
            ):
                plans[name] = [r[0] for r in c.execute("EXPLAIN " + query, args).fetchall()]
            quiz.sweep(c, quiz.auth.now())
            assert c.execute("SELECT COUNT(*) n FROM ce_activity_links").fetchone()["n"] >= 5
            assert (
                c.execute(
                    "SELECT COUNT(*) n FROM ce_assistant_drafts WHERE content LIKE 'gAAAA%'"
                ).fetchone()["n"]
                >= 5
            )
            c.execute("DELETE FROM classroom_live_activities WHERE id=?", (activities[-1],))
            quiz.sweep(c, quiz.auth.now())
            assert not c.execute(
                "SELECT * FROM ce_activity_links WHERE activity_id=?", (activities[-1],)
            ).fetchone()
            assert (
                c.execute(
                    "SELECT content FROM ce_assistant_drafts WHERE activity_id=?", (activities[-1],)
                ).fetchone()[0]
                == ""
            )
        return {
            "plans": plans,
            "delete_cleanup": True,
            "replays": 100,
            "single_activity": True,
            "created_notifications_for_same_draft": 1,
            "race": [other, published.status_code],
            "active_cap": 6,
            "rooms": 5,
            "answers": 200,
            "correct": 100,
            "double_migration": True,
            "delivery_mock": True,
        }


def main():
    lab.guard_dotenv_loading()
    lab._network_guard()
    with tempfile.TemporaryDirectory(dir=lab.scratch_root(), prefix="ce-quiz-") as root:
        lab.isolate_sqlite_environment(Path(root))
        for name in list(os.environ):
            if name.startswith("CLASSECHO_"):
                os.environ.pop(name)
        with lab.OwnedPostgresRuntime(
            lab.report_path(".codex-temp/evidence/ce-quiz-pg"), prefix="ce-quiz-"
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
                CLASSECHO_QUIZ_DRAFTS="1",
            )
            result = lab.exercise(owned, lambda client, db, rooms: trial(client, db, rooms))
            owned.write_evidence_json("result.json", result)
            print(owned.target, result)
    assert owned.cleanup_result["status"] == "removed"


if __name__ == "__main__":
    main()
