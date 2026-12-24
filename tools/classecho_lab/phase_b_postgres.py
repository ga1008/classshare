"""Exercise the actual run/identity/evidence transactions on a fresh, loopback-only PostgreSQL."""

import argparse
import hashlib
import json
import os
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from _paths import report_path, scratch_root

from tools.capacity_poll_postgres_probe import _network_guard
from tools.isolated_environment import guard_dotenv_loading, isolate_sqlite_environment
from tools.native_postgres_temp import OwnedPostgresRuntime


def key():
    return uuid4().hex


def exercise(owned, *, actions=False, grants=False, class_size=200, reconnect=None, pool_size=12):
    from fastapi import HTTPException
    from psycopg import connect, sql
    from psycopg_pool import ConnectionPool

    from classroom_app.db.postgres import (
        LanSharePostgresConnection,
        sqlite_compatible_dict_row,
    )
    from classroom_app.schemas import classecho as m
    from classroom_app.db.schema_behavior_inbox import ensure_behavior_inbox_schema
    from classroom_app.services import classecho_activity, behavior_inbox_service, behavior_tracking_service
    from classroom_app.services import classecho_evidence as ev
    from classroom_app.services import classecho_identity as auth
    from classroom_app.services import classecho_runs as service
    from tools.classecho_lab.phase_b_fixture import device, seed

    schema = "ce_test_" + key()
    kwargs = {
        "host": "127.0.0.1",
        "port": owned.port,
        "user": "rehearsal_admin",
        "dbname": "postgres",
        "connect_timeout": 4,
    }
    with connect(**kwargs, autocommit=True) as admin:
        path, host, port = admin.execute(
            "SELECT current_setting('data_directory'),current_setting('listen_addresses'),current_setting('port')"
        ).fetchone()
        if (
            Path(path).resolve() != owned.cluster
            or host != "127.0.0.1"
            or int(port) != owned.port
        ):
            raise RuntimeError("Unverified cluster")
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    stats = {"pool": pool_size, "logical_students": 200, "production": False}

    def init(raw):
        raw.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
        raw.execute("SET statement_timeout='12s'")
        raw.execute("SET lock_timeout='8s'")
        raw.commit()

    def race(items, fn):
        barrier = threading.Barrier(len(items))

        def worker(i):
            barrier.wait(timeout=20)
            start = time.monotonic()
            try:
                with db() as c:
                    admitted = time.monotonic()
                    result = fn(c, i)
            except HTTPException as e:
                result = e.status_code
            return (
                result,
                round(1000 * (time.monotonic() - start), 1),
                round(1000 * (admitted - start), 1),
            )

        with ThreadPoolExecutor(len(items)) as pool:
            return list(pool.map(worker, items))

    def db():
        return LanSharePostgresConnection(pool.getconn(), pool=pool)

    def cmd():
        return m.Command(command_id=key(), epoch=1, version=1, deadline=auth.now() + 90)

    try:
        with ConnectionPool(
            kwargs={**kwargs, "row_factory": sqlite_compatible_dict_row},
            min_size=pool_size,
            max_size=pool_size,
            configure=init,
        ) as pool:
            pool.wait()
            with db() as c:
                seed(c, "fixture")
                # Complete the synthetic timed-assessment schema before warming pooled statements.
                for col in ("starts_at","auto_close","late_submission_enabled","late_submission_until"):
                    c.execute("ALTER TABLE assignments ADD COLUMN IF NOT EXISTS "+col+" TEXT")
                ensure_behavior_inbox_schema(c)
                teachers = [device(c)["token"] for _ in range(2)]
                students = [device(c, "student", i)["token"] for i in range(1, 201)]
                phone = auth.mp.issue_mp_session(
                    c, user_role="teacher", user_pk=1, openid="teacher"
                )
            with patch.object(auth, "get_db_connection", db):
                q = auth.start("Lab", "127.0.0.1")
                approve = m.Approval(ticket=q["ticket"], pin=q["pin"], allow=True)
                proof = m.Proof(ticket=q["ticket"], proof=q["proof"])
                with db() as c:
                    a, _ = auth.inspect_mobile(c, phone, q["ticket"])
                auth.confirm(phone, approve, a)
                winners = race(range(24), lambda c, i: auth.redeem(c, proof))
                assert sum(isinstance(x, dict) for x, _, _ in winners) == 1
                assert sum(x == 410 for x, _, _ in winners) == 23
                stats["redemption_winners"] = 1

            if actions or grants:
                from tools.classecho_lab.companion.storm import exercise_actions
                stats["logical_students"] = class_size
                stats["actions"] = exercise_actions(db, teachers[0], students[:class_size], grants=grants)
                return stats

            from tools.classecho_lab.companion.storm import exercise as locator_storm
            stats["locator"] = locator_storm(db, students)

            def start(c, i):
                return service.create(
                    c,
                    auth.bearer(c, teachers[i], write=True),
                    m.Create(
                        command_id=key(),
                        offering=11,
                        lesson=51,
                        deadline=auth.now() + 90,
                    ),
                )

            results = race([0, 1], start)
            assert sum(x == 409 for x, _, _ in results) == 1
            th, r = next(
                (teachers[i], x)
                for i, (x, _, _) in enumerate(results)
                if isinstance(x, dict)
            )
            rid = r["run_id"]
            stats["active_runs"] = 1
            from tools.classecho_lab.companion.storm import surface_race
            stats["surface"] = surface_race(db, th)
            network = {"ip": "192.0.2.100", "source": "direct"}
            for stage, fn in (
                (
                    "join",
                    lambda c, t: service.execute(
                        c, auth.bearer(c, t, write=True), rid, "join", cmd(), join_network=network
                    ),
                ),
                (
                    "refresh",
                    lambda c, t: service.snapshot(c, auth.bearer(c, t), rid, 0),
                ),
            ):
                results = race(students, fn)
                assert all(
                    isinstance(x, dict) and x["run_id"] == rid for x, _, _ in results
                )
                stats[stage] = {
                    "p95_ms": sorted(x[1] for x in results)[189],
                    "admission_p95_ms": sorted(x[2] for x in results)[189],
                    "max_ms": max(x[1] for x in results),
                }
            from tools.classecho_lab.phase_b_fixture import seed_invitations
            from classroom_app.services import classecho_learning
            with db() as c:
                seed_invitations(c)

            def invitations(c, token):
                d = auth.bearer(c, token)
                snapshot = service.snapshot(c, d, rid, 0, invitation_reader=classecho_learning.invitations)
                invitations = snapshot["invitations"]
                assert [i["kind"] for i in invitations] == (["quiz", "poll"] if d["actor"] == 1 else ["quiz"])
                return len(json.dumps(snapshot).encode())

            results = race(students, invitations)
            assert len(results) == 200 and all(size > 300 for size, _, _ in results)
            stats["learning"] = {
                "students": len(results),
                "p95_ms": sorted(x[1] for x in results)[189],
                "max_ms": max(x[1] for x in results),
                "max_bytes": max(x[0] for x in results),
            }
            with patch.dict(os.environ, CLASSECHO_COMPACT="1"):
                def repeated(c, token, delta):
                    d = auth.bearer(c, token)
                    previous = service.snapshot(c, d, rid, 0, compact=True, invitation_reader=classecho_learning.invitations,
                                                invite_delta=delta)
                    reply = service.snapshot(c, d, rid, previous["cursor_no"], compact=True,
                                             invitation_reader=classecho_learning.invitations,
                                             projection=previous["projection"], invite_delta=delta)
                    assert reply["same"] and ("invitations" in reply) != delta
                    return len(json.dumps(reply,separators=(",",":")).encode())
                for delta in (False, True):
                    results = race(students, lambda c, token: repeated(c, token, delta))
                    assert all(size > 100 for size, _, _ in results)
                    stats["delta" if delta else "legacy"] = dict(
                        students=len(results), response_bytes=sum(x[0] for x in results),
                        pair_p95_ms=sorted(x[1] for x in results)[189])
            if reconnect:
                from m3_reconnect import exercise as recover
                with patch.dict(os.environ, CLASSECHO_COMPACT="1"):
                    stats["reconnect"]=recover(db,students,rid,reconnect)
            # Stress the actual PG admission transaction; leave projection to the
            # full-schema desktop lab instead of starting a worker on the mini schema.
            intake = behavior_inbox_service.BehaviorWritePipeline(behavior_tracking_service._record_behavior_batch_in_connection)
            body = m.ActivityBatch(batch_id=key(), epoch=1, events=[{"kind": "enter", "at": int(time.time()*1000)}])
            with patch.object(intake, "start"), patch.object(behavior_tracking_service, "_get_behavior_write_pipeline", return_value=intake):
                for stage in ("intake", "retry"):
                    results = race(students, lambda c,t: classecho_activity.receive(
                        c, auth.bearer(c, t, write=True), rid, body, network))
                    assert all(isinstance(x, dict) and x["saved"] for x, _, _ in results)
                    stats[stage] = {"p95_ms": sorted(x[1] for x in results)[189], "max_ms": max(x[1] for x in results)}
            with db() as c:
                assert c.execute("SELECT COUNT(*) FROM behavior_write_inbox").fetchone()[0] == 200
                assert c.execute("SELECT COUNT(*) FROM login_attendance_access WHERE action_kind='operation'").fetchone()[0] == 200
                assert c.execute("SELECT COUNT(*) FROM login_attendance_access WHERE action_kind=''").fetchone()[0] == 200
            rec = key()
            with db() as c:
                d = auth.bearer(c, th, write=True)
                assert service.snapshot(c, d, rid, 0)["members"] == 200
                ev.mutate(
                    c,
                    d,
                    rec,
                    "register",
                    m.Registration(
                        request_id=key(), run_id=rid, base_rev=0, storage_confirmed=True
                    ),
                )
            segment = m.Segment(
                seq=1,
                start_ms=0,
                end_ms=11,
                body="fixture",
                origin="teacher",
                uncertain=False,
            )
            batch = m.Batch(request_id=key(), rev=1, segments=[segment])
            results = race(
                range(16),
                lambda c, i: ev.mutate(
                    c, auth.bearer(c, th, write=True), rec, "batches", batch
                ),
            )
            assert all(x == {"rev": 1, "watermark": 1} for x, _, _ in results)
            checksum = hashlib.sha256(
                (auth.canonical(segment.model_dump()) + "\n").encode()
            ).hexdigest()
            with db() as c:
                ev.mutate(
                    c,
                    auth.bearer(c, th, write=True),
                    rec,
                    "seal",
                    m.Seal(
                        request_id=key(),
                        rev=1,
                        total=1,
                        digest=checksum,
                        duration_ms=20,
                    ),
                )
            stats["concurrent_batch_retries"] = 16
            approval = m.GrantEvidence(rev=1, digest=checksum, grant_version=0)
            results = race(
                range(16),
                lambda c, i: ev.grant_model(
                    c, auth.bearer(c, teachers[i % 2], write=True), rec, approval
                ),
            )
            assert sum(x == 409 for x, _, _ in results) == 15
            stats["grant_winners"] = 1
            results = race(
                range(40),
                lambda c, i: (
                    ev.revoke_model(c, auth.bearer(c, th, write=True), rec)
                    if i == 0
                    else ev.resolve(c, auth.bearer(c, th), rec, 1, 1)
                ),
            )
            assert all(x == 403 or isinstance(x, dict) for x, _, _ in results)
            results = race(
                range(40), lambda c, i: ev.resolve(c, auth.bearer(c, th), rec, 1, 1)
            )
            assert all(x == 403 for x, _, _ in results)
            stats["rejected_after_revocation"] = 40
            from classroom_app.services import classecho_lan as lan

            with patch.dict(os.environ, CLASSECHO_ENABLED="1", CLASSECHO_LAN="1",
                            CLASSECHO_LAN_CIDRS="127.0.0.0/24"):
                tokens = [th, *students[:41]]
                nodes = {}

                def pulse(c, i, **options):
                    return lan.pulse(c, auth.bearer(c, tokens[i], write=True), rid,
                                     m.LanPulse(epoch=1, version=2, node=nodes.get(i), **options,
                                                address="127.0.0.1", port=20000+i, pin=f"{i:064x}"))

                with db() as c:
                    service.execute(c, auth.bearer(c, th, write=True), rid, "policy",
                                    m.Policy(**cmd().model_dump(), capabilities=["watch","submit"], seconds=300))
                    nodes[0] = pulse(c, 0)["node"]
                entrance = race(range(1, 42), pulse)
                assert sum(r[0] == 409 for r in entrance) == 1
                nodes.update({i: r[0]["node"] for i, r in enumerate(entrance, 1) if isinstance(r[0], dict)})
                assert len(nodes) == 41
                with db() as c:
                    for kind in ("present", "distribute"):
                        lan.command(c, auth.bearer(c, th, write=True), rid,
                                    m.LanCommand(**(cmd().model_dump() | {"version": 2}),
                                                 node=nodes[0], action=kind))
                refresh = []
                for _ in range(5):
                    batch = race(list(nodes), pulse)
                    assert len(batch[0][0]["items"]) == 80
                    assert all(len(x["items"]) == 2 and not x["peers"] for x, _, _ in batch[1:])
                    refresh.extend(t for _, t, _ in batch)
                stats["lan"] = {"connections": 40, "over_capacity_rejected": 1,
                                "admission_max_ms": max(t for _, t, _ in entrance),
                                "refreshes": len(refresh), "p95_ms": sorted(refresh)[194],
                                "max_ms": max(refresh)}
                if reconnect:
                    from m3_reconnect import compare
                    with patch.dict(os.environ, CLASSECHO_COMPACT="1"):
                        stats["pulse_comparison"] = compare(connect,kwargs,race,nodes,pulse)
            end = cmd().model_copy(update={"version": 2})
            results = race(
                range(20),
                lambda c, i: service.execute(
                    c, auth.bearer(c, th, write=True), rid, "end", end
                ),
            )
            assert all(
                isinstance(x, dict) and x["status"] == "ended" for x, _, _ in results
            )
            with db() as c:
                assert (
                    c.execute(
                        "SELECT COUNT(*) FROM ce_events WHERE kind='ended'"
                    ).fetchone()[0]
                    == 1
                )
                assert (
                    c.execute(
                        "SELECT COUNT(*) FROM ce_participants WHERE departed IS NULL"
                    ).fetchone()[0]
                    == 0
                )
                assert c.execute("SELECT COUNT(*) FROM ce_segments").fetchone()[0] == 1
                assert c.execute("SELECT COUNT(*) FROM ce_lan_nodes").fetchone()[0] == 0
                assert c.execute("SELECT COUNT(*) FROM ce_lan_edges WHERE state='stopped'").fetchone()[0] == 80
            stats["end_events"] = 1
            with db() as c:
                new_run = start(c, 0)["run_id"]
                assert (
                    len(
                        service.catalog(c, auth.bearer(c, teachers[0]), "2026-12-14")[
                            "items"
                        ]
                    )
                    == 2
                )

            def join_or_end(c, index):
                role_token = teachers[0] if index == 0 else students[index - 1]
                return service.execute(
                    c,
                    auth.bearer(c, role_token, write=True),
                    new_run,
                    "end" if index == 0 else "join",
                    cmd(),
                )

            mixed = race(range(41), join_or_end)
            assert mixed[0][0]["status"] == "ended"
            assert all(isinstance(x, dict) or x == 410 for x, _, _ in mixed[1:])
            with db() as c:
                assert not c.execute(
                    "SELECT 1 FROM ce_participants WHERE departed IS NULL"
                ).fetchone()
                c.execute(
                    "UPDATE ce_runs SET expires=1 WHERE run_id=?",
                    (start(c, 0)["run_id"],),
                )
                assert service.reap_expired(c) == 1
                assert service.reap_expired(c) == 0
            stats["join_against_end"] = {
                "joined": sum(isinstance(x, dict) for x, _, _ in mixed[1:]),
                "blocked": sum(x == 410 for x, _, _ in mixed[1:]),
                "left_active": 0,
            }
            writers = []
            with db() as c:
                for actor in range(101, 125):
                    c.execute(
                        "INSERT INTO teachers VALUES(?,?,?,1,?)",
                        (actor, "Test", f"lab{actor}@example.invalid", "fixture"),
                    )
                    c.execute(
                        "INSERT INTO class_offerings VALUES(?,?,1,1,'Fall')",
                        (actor, actor),
                    )
                    c.execute(
                        "INSERT INTO class_offering_sessions(id,class_offering_id,order_index,title,session_date) VALUES(?,?,1,'Lab','2026-12-14')",
                        (actor, actor),
                    )
                    issued = device(c, actor=actor)
                    teacher = auth.bearer(c, issued["token"], write=True)
                    room = service.create(
                        c,
                        teacher,
                        m.Create(
                            command_id=key(),
                            offering=actor,
                            lesson=actor,
                            deadline=auth.now() + 80,
                        ),
                    )
                    service.execute(c, teacher, room["run_id"], "end", cmd())
                    writers.append((issued["token"], room["run_id"], key()))
            sample = [
                m.Segment(
                    seq=i + 1,
                    start_ms=i * 12000,
                    end_ms=(i + 1) * 12000,
                    body="合成课堂数据。" * 10,
                    origin="unknown",
                    uncertain=True,
                )
                for i in range(450)
            ]
            sha = hashlib.sha256(
                "".join(
                    auth.canonical(part.model_dump()) + "\n" for part in sample
                ).encode()
            ).hexdigest()

            def submit(c, source):
                token, room, target = source

                def write(kind, payload):
                    receipt = ev.mutate(
                        c, auth.bearer(c, token, write=True), target, kind, payload
                    )
                    c.commit()
                    return receipt

                write(
                    "register",
                    m.Registration(
                        request_id=key(),
                        run_id=room,
                        base_rev=0,
                        storage_confirmed=True,
                    ),
                )
                for pos in range(0, len(sample), 12):
                    assert write(
                        "batches",
                        m.Batch(
                            request_id=key(), rev=1, segments=sample[pos : pos + 12]
                        ),
                    )["watermark"] == min(pos + 12, 450)
                assert write(
                    "seal",
                    m.Seal(
                        request_id=key(),
                        rev=1,
                        total=450,
                        digest=sha,
                        duration_ms=5400000,
                    ),
                )["sealed"]
                view = ev.archive(c, auth.bearer(c, token), 0)
                assert [row["recording_id"] for row in view["items"]] == [target]
                return True

            sync = race(writers, submit)
            assert all(x is True for x, _, _ in sync)
            stats["parallel_archive"] = {
                "teachers": len(sync),
                "segments": 450 * len(sync),
                "separate_commits": 40 * len(sync),
                "p95_ms": sorted(x[1] for x in sync)[22],
                "max_ms": max(x[1] for x in sync),
            }
    finally:
        with connect(**kwargs, autocommit=True) as admin:
            admin.execute(
                sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema))
            )
            stats["removed"] = (
                admin.execute("SELECT to_regnamespace(%s)", (schema,)).fetchone()[0]
                is None
            )
    return stats


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    p.add_argument("--pool-size", type=int, choices=[4,12], default=12)
    p.add_argument("--actions", action="store_true")
    p.add_argument("--reconnect",type=Path,help="Path to ClassEcho; run E07/E08 against isolated PG")
    p.add_argument("--grants", action="store_true", help="Also issue public devices after simulated password verification")
    p.add_argument("--class-size", type=int, choices=[40,200], default=200)
    p.add_argument("--two-cpus", action="store_true", help="Constrain this lab launcher and its children, not system settings")
    args = p.parse_args()
    if args.class_size!=200 and not (args.actions or args.grants):
        p.error("--class-size is only for the handoff scenario")
    if args.two_cpus:
        import psutil
        process = psutil.Process()
        process.cpu_affinity(process.cpu_affinity()[:2])
        assert len(process.cpu_affinity()) == 2
    report = report_path(args.output)
    guard_dotenv_loading()
    _network_guard()
    with tempfile.TemporaryDirectory(dir=scratch_root(), prefix="phase-b-") as root:
        isolate_sqlite_environment(Path(root))
        reconnect=None
        if args.reconnect:
            from m3_reconnect import probe
            reconnect=probe(args.reconnect.resolve(strict=True),Path(root))
        with OwnedPostgresRuntime(report.parent, prefix="ce-pg-") as owned:
            owned.start()
            os.environ.update(
                DB_ENGINE="postgres",
                POSTGRES_BACKEND_READY="true",
                POSTGRES_POOL_ENABLED="false",
                DATABASE_URL=f"postgresql://rehearsal_admin@127.0.0.1:{owned.port}/postgres",
                SECRET_KEY="local-ce-lab",
            )
            result = exercise(owned, actions=args.actions, grants=args.grants, class_size=args.class_size, reconnect=reconnect, pool_size=args.pool_size)
            if args.two_cpus:
                result["logical_cpu_limit"] = len(process.cpu_affinity())
    report.write_text(json.dumps(result, indent=2))
    print(result)
