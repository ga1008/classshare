"""A13/R4 mixed-load rehearsal against one owned, loopback-only PostgreSQL.

Real ClassEcho ASGI reads and poll service. Submission and quiz UPSERTs model
database contention only; this is not file upload, media or browser acceptance.
"""

import asyncio
import os
import tempfile
import time
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from assistant_postgres import (
    BASE, ROOMS, STUDENTS, OwnedPostgresRuntime, _network_guard, command, elapsed_ms, exercise,
    guard_dotenv_loading, headers, isolate_sqlite_environment, ledger, quantiles, report_path,
    require, scratch_root,
)


def seed(c, rooms):
    from classroom_app.db.schema_polls import ensure_poll_schema

    for sql in (
        "ALTER TABLE teachers ADD COLUMN is_super_admin INTEGER DEFAULT 0",
        "ALTER TABLE submissions ADD UNIQUE(assignment_id,student_pk_id)",
        """CREATE TABLE classroom_live_activities(id INTEGER PRIMARY KEY,class_offering_id INTEGER,
           kind TEXT,title TEXT,status TEXT,created_by_teacher_id INTEGER,created_at TEXT,started_at TEXT)""",
        """CREATE TABLE classroom_live_options(id INTEGER PRIMARY KEY,activity_id INTEGER,
           is_correct INTEGER,sort_order INTEGER)""",
        """CREATE TABLE classroom_live_responses(activity_id INTEGER,student_id INTEGER,option_id INTEGER,
           created_at TEXT,PRIMARY KEY(activity_id,student_id))""",
        """CREATE TABLE classroom_live_help_signals(id INTEGER PRIMARY KEY,class_offering_id INTEGER,
           student_id INTEGER,signal_type TEXT,status TEXT,updated_at TEXT)""",
        """CREATE TABLE classroom_live_questions(activity_id INTEGER,class_offering_id INTEGER,
           status TEXT,is_anonymous INTEGER,created_at TEXT)""",
        "UPDATE ce_runs SET created=created-60",
    ):
        c.execute(sql)
    ensure_poll_schema(c)
    stamp = datetime.now().replace(microsecond=0).isoformat()
    for r in rooms:
        room, offering = r["room"], r["offering"]
        aid = 10 * room + 2
        first = 1 + room * STUDENTS
        r["quiz"] = aid
        r["query"] = (r["path"] + f"/assistant/insights?epoch=1&version=1&activity={aid}"
                      f"&compare={aid - 1}&qna={aid + 1}")
        for item in (aid - 1, aid, aid + 1):
            kind = "quiz" if item <= aid else "qna"
            c.execute("INSERT INTO classroom_live_activities VALUES(?,?,?,?,?,?,?,?)",
                      (item, offering, kind, f"小测 {room}", "active", 100 + room, stamp, stamp))
            if kind == "quiz":
                for index in range(2):
                    c.execute("INSERT INTO classroom_live_options VALUES(?,?,?,?)",
                              (item * 2 + index, item, index, index))
        c.execute("INSERT INTO classroom_live_questions VALUES(?,?,'open',1,?)", (aid + 1, offering, stamp))
        if r["pupils"]:
            c.executemany("INSERT INTO classroom_live_responses VALUES(?,?,?,?)", [
                (aid - 1, first + i, 2 * (aid - 1) + (i % 2), stamp) for i in range(20 + room)])
            c.execute("INSERT INTO classroom_live_help_signals VALUES(?,?,?,'help','active',?)",
                      (room, offering, first, stamp))


async def scenario(client, db, all_rooms):
    from classroom_app.services import classecho_identity as auth
    from classroom_app.services import poll_service as polls

    async def call(token, url, *, body=None, expected=(200,)):
        res = await client.request("POST" if body else "GET", BASE + url, headers=headers(token), json=body)
        require(res.status_code in expected, f"Unexpected HTTP {res.status_code} expected {expected}")
        require("NEVER_SHARE" not in res.text, "Sensitive field returned")
        if res.is_success:
            require(res.headers.get("cache-control") == "no-store", "Cacheable response")
        return res

    rooms, burst = all_rooms[:ROOMS], all_rooms[-1]
    os.environ.update(CLASSECHO_ASSISTANT_PILOT="1", CLASSECHO_ASSISTANT_PROFILES=",".join(
        str(room["offering"]) + "=enhanced" for room in all_rooms))
    clients = []
    for r in all_rooms:
        opened = await call(r["host"], "classroom-runs", body=command(offering=r["offering"], lesson=r["lesson"]))
        r["path"] = "runs/" + opened.json()["run_id"]
        for token in r["pupils"]:
            clients.append((r, token, len(clients) + 1))
    await asyncio.gather(*(call(t, r["path"] + "/join", body=command(epoch=1, version=1)) for r, t, _ in clients))
    with db() as c:
        seed(c, all_rooms)
    initial = ledger(db)
    samples = {g: {"snapshot": [], "vote": [], "submission_quiz": []} for g in ("off", "on")}
    reads = []

    async def insights(r, record=True):
        start = time.perf_counter()
        data = (await call(r["host"], r["query"])).json()
        if record:
            reads.append(elapsed_ms(start))
        count, current = r["room"], data["current"]
        require(data["offering"] == r["offering"] and data["lesson"] == r["lesson"]
                and data["eligible"] == STUDENTS and current["id"] == r["quiz"]
                and current["answered"] == sum(x["count"] for x in current["options"]) <= STUDENTS
                and current["correct"] == current["options"][1]["count"]
                and data["previous"]["answered"] == 20 + count
                and data["questions"]["anonymous"] == data["signals"]["help"] == 1
                and all(a["title"] == f"小测 {count}" for a in data["activities"]), "Wrong classroom or count")
        return current

    async def snapshot(r, token, group):
        start = time.perf_counter()
        data = (await call(token, r["path"] + "?compact=true")).json()
        if group:
            samples[group]["snapshot"].append(elapsed_ms(start))
        require(data["offering"] == r["offering"] and "questions" not in data, "Snapshot scope")

    def vote(r, sid):
        with db() as c:
            polls.vote(c, r["poll"], {"id": sid, "role": "student"}, [r["option"]])

    def submit(r, sid, wave):
        aid = r["quiz"]
        with db() as c:
            c.execute("""INSERT INTO submissions(assignment_id,student_pk_id,status) VALUES(?,?,'submitted')
                         ON CONFLICT(assignment_id,student_pk_id) DO UPDATE SET status=excluded.status""",
                      (r["offering"], sid))
            c.execute("""INSERT INTO classroom_live_responses VALUES(?,?,?,?)
                         ON CONFLICT(activity_id,student_id) DO UPDATE SET option_id=excluded.option_id""",
                      (aid, sid, 2 * aid + ((sid + wave) % 2), datetime.now().replace(microsecond=0).isoformat()))

    async def pupil(r, sid, wave, group):
        start = time.perf_counter()
        await asyncio.to_thread(vote, r, sid)
        if group:
            samples[group]["vote"].append(elapsed_ms(start))
        start = time.perf_counter()
        await asyncio.to_thread(submit, r, sid, wave)
        if group:
            samples[group]["submission_quiz"].append(elapsed_ms(start))

    # Warm-up first, then balanced AB/BA ordering. Both groups use the same
    # number of voters, pre-existing quiz responses and rows for resubmission.
    sequence = (None, "off", "on", "on", "off", "on", "off", "off", "on")
    for wave, group in enumerate(sequence):
        with db() as c:
            for r in rooms:
                poll = polls.create_poll(c, {"id": 100 + r["room"], "role": "teacher"}, dict(
                    title="合成投票", description="", vote_type="single", deadline_at=None, allow_change=False,
                    max_changes=0, result_visibility="after_close", options=["A", "B"], status="active",
                    class_offering_ids=[r["offering"]]), origin=polls.ORIGIN_MANAGEMENT)
                r.update(poll=poll["id"], option=poll["options"][0]["id"])
        jobs = [pupil(r, sid, wave, group) for r, _, sid in clients]
        jobs.extend(snapshot(r, token, group) for r, token, _ in clients[:STUDENTS])
        if group != "off":
            jobs.extend(insights(r, record=bool(group)) for r in rooms)
        await asyncio.gather(*jobs)
        with db() as c:
            n = c.execute("SELECT COUNT(*) FROM poll_ballots").fetchone()[0]
            require(n == (wave + 1) * len(clients), "Dropped votes")
    final = await asyncio.gather(*(insights(r, record=False) for r in rooms))
    require(all(i["answered"] == STUDENTS and i["correct"] == STUDENTS // 2 for i in final), "Dropped samples")
    await asyncio.gather(*(call(token, r["query"], expected=(403,)) for r, token, _ in clients))
    for i, r in enumerate(rooms):
        other = rooms[(i + 1) % len(rooms)]
        await call(r["host"], other["query"], expected=(403,))
        await call(r["host"], r["path"] + "/assistant/insights?epoch=1&version=1&activity=" + str(other["quiz"]),
                   expected=(409,))
    with patch.object(auth, "now", return_value=auth.now()):
        results = await asyncio.gather(*(call(burst["host"], burst["query"], expected=(200, 429)) for _ in range(40)))
    require(sum(res.status_code == 200 for res in results) == 24, "Host burst not bounded")
    require(ledger(db) == {**initial, "submissions": len(clients)}, "Unexpected business writes")
    stats = {group: {kind: quantiles(series) for kind, series in data.items()} for group, data in samples.items()}
    delta = {k: round(100 * (stats["on"][k]["p95_ms"] / stats["off"][k]["p95_ms"] - 1), 2) for k in samples["off"]}
    return dict(rooms=len(rooms), students=len(clients), simultaneous_snapshots=STUDENTS, groups=stats,
                insights=quantiles(reads), p95_change_pct=delta, blocked_students=len(clients),
                rate_limit_rejections=16, limit_pass=max(delta.values()) <= 15, real_media=False,
                load="ASGI snapshots and insights, poll service, synthetic submission and quiz SQL")


def main():
    guard_dotenv_loading()
    _network_guard()
    target = report_path(".codex-temp/evidence/ce-insights-pg")
    with tempfile.TemporaryDirectory(dir=scratch_root(), prefix="ce-r4-") as scratch:
        isolate_sqlite_environment(Path(scratch))
        for key in list(os.environ):
            if key.startswith("CLASSECHO_"):
                os.environ.pop(key)
        with OwnedPostgresRuntime(target, prefix="ce-r4-") as pg:
            print("Evidence", pg.target, flush=True)
            pg.start()
            os.environ.update(DB_ENGINE="postgres", SECRET_KEY="isolated-classroom-insights-2026-test",
                              POSTGRES_BACKEND_READY="true", POSTGRES_POOL_ENABLED="false",
                              DATABASE_URL=f"postgresql://rehearsal_admin@127.0.0.1:{pg.port}/postgres",
                              CLASSECHO_ENABLED="1", CLASSECHO_ASSISTANT="1", CLASSECHO_INSIGHTS="1", CLASSECHO_COMPACT="1")
            report = exercise(pg, scenario)
            pg.write_evidence_json("result.json", report)
    require(pg.cleanup_result["status"] == "removed", "Temporary PG cleanup")
    print("P95 change (%)", report["p95_change_pct"], "insights", report["insights"], "cleanup=removed")
    require(report["limit_pass"], "P95 increase exceeded 15%")


if __name__ == "__main__":
    main()
